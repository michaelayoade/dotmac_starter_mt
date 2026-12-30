"""A large export becomes one queued task run, as the online role.

The runner that executes the run is the timers module's; this proves the path up
to the queued run: the record, the run row and its wake-up, in one transaction.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_durable_timers import list_runs
from dotmac_durable_timers.manifest import module as timers
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files
from dotmac_kernel import audit_actions, setting_domains, source_applications
from dotmac_kernel import contributions as contribution_state
from dotmac_kernel import outbox_event_types as outbox_state
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_reporting import Dataset, DatasetPage, Viewer
from dotmac_reporting.contracts import SourceColumn
from dotmac_reporting.exports import (
    INLINE_ROWS,
    ExportFormat,
    ExportPorts,
    ExportState,
    install_export_ports,
    request_export,
)
from dotmac_reporting.manifest import module as reporting
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    TIMER_VERSIONS,
    _make_tenant,
    _superuser_url,
    _tenant_session,
    _url_for,
)

PACKAGES = Path(REPO_ROOT) / "packages"
VERSIONS = " ".join(
    str(PACKAGES / f"dotmac-{name}/src/dotmac_{name}/migrations/versions")
    for name in ("files", "reporting")
)


class Reader:
    def count(self, db, scope, query) -> int:
        return 3

    def page(self, db, scope, query) -> DatasetPage:
        return DatasetPage([{"id": str(n), "name": "a"} for n in range(3)])


@contextmanager
def snapshot_of(url: str, tenant_id: uuid.UUID) -> Iterator[Session]:
    """``ExportPorts.snapshot``: one repeatable-read view of the tenant."""
    engine = create_engine(url)
    session = Session(
        engine.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        )
    )

    @event.listens_for(session, "after_begin")
    def _scope(_session, _transaction, connection) -> None:
        connection.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_id)},
        )

    try:
        with session as db:
            yield db
    finally:
        engine.dispose()


def _make_person(admin_url: str, tenant_id: uuid.UUID) -> uuid.UUID:
    engine = create_engine(admin_url)
    with Session(engine) as db:
        party = Party(
            tenant_id=tenant_id, party_type=PartyType.person, display_name="Asker"
        )
        db.add(party)
        db.commit()
        person = party.id
    engine.dispose()
    return person


def _config():
    from alembic.config import Config

    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS} {VERSIONS}",
    )
    config.attributes["module_plane_selections"] = tuple(
        ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
        for code in ("durable_timers", "files", "reporting")
    )
    return config


@pytest.fixture
def urls() -> Iterator[tuple[str, str]]:
    from alembic import command

    superuser = _superuser_url()
    name = f"export_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in ("app_user", "platform_api", "outbox_dispatcher"):
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    try:
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(_config(), "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


@pytest.fixture
def composed(
    kept_catalogues: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[None]:
    orders = ModuleManifest(
        code="orders",
        version="1.0.0",
        dependencies=("reporting",),
        datasets=(
            Dataset(
                "orders.all",
                "Orders",
                (SourceColumn("name"), SourceColumn("id", private=True)),
                "orders.read",
                Reader(),
                export_permission="orders.export",
                key="id",
                order=("id",),
            ),
        ),
    )
    manifests = [files, timers, reporting, orders]
    monkeypatch.setattr(contribution_state, "_active", None)
    install_contributions(ContributionRegistry(manifests))
    for state, registry in (
        (outbox_state, outbox_state.OutboxEventTypeRegistry),
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(
            state, "_active_registry", registry.from_manifests(manifests)
        )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    install_export_ports(
        ExportPorts(
            LocalDiskStorageProvider(tmp_path),
            background=True,
            events=None,  # type: ignore[arg-type]
            # Only queued here: nothing is read.
            snapshot=None,  # type: ignore[arg-type]
        )
    )
    yield
    install_export_ports(None)


def test_a_large_export_is_one_queued_run(urls, composed) -> None:
    admin_url, app_url = urls
    tenant = _make_tenant(admin_url)
    scope = TenantScope(tenant)
    person = _make_person(admin_url, tenant)
    with _tenant_session(app_url, tenant) as db:
        upsert_by_key(
            db, INLINE_ROWS.domain, INLINE_ROWS.key, 2, tenant_id=scope.tenant_id
        )
        view = request_export(
            db,
            scope=scope,
            viewer=Viewer(person, lambda _code: True, "staff"),
            dataset_code="orders.all",
            file_format=ExportFormat.CSV,
            now=datetime.now(UTC),
        )
        assert view.state == ExportState.WAITING
        [run] = list_runs(db, tenant_id=tenant)
        assert (run.task, run.lane, run.status) == (
            "reporting:export",
            "reports",
            "queued",
        )
        assert run.arg_names == ("export_id",)
        assert run.requested_by == str(person)
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM public.outbox_events WHERE event_type = "
                    "'durable_timers.task_due.reports.v1'"
                )
            )
            == 1
        )


def test_the_export_columns_go_up_and_down_on_a_filled_table(urls) -> None:
    from alembic import command

    admin_url, _ = urls
    tenant = _make_tenant(admin_url)
    engine = create_engine(admin_url)

    def run(statement: str, **given) -> list:
        with engine.begin() as connection:
            result = connection.execute(text(statement), given)
            return list(result) if result.returns_rows else []

    def add() -> None:
        run(
            "INSERT INTO mod_reporting.export_records (id, tenant_id, dataset_code, file_format, "
            "columns, filters, requested_by, requested_at, state, row_count) "
            "VALUES (gen_random_uuid(), :t, 'orders.all', 'csv', '[]', '{}', "
            "gen_random_uuid(), now(), 'ready', 1)",
            t=tenant,
        )

    command.downgrade(_config(), "reporting@rp_0009_file_layouts")
    add()
    command.upgrade(_config(), "heads")
    assert [r[0] for r in run("SELECT audience FROM mod_reporting.export_records")] == [
        "staff"
    ]
    command.downgrade(_config(), "reporting@rp_0009_file_layouts")
    command.upgrade(_config(), "heads")
    run(
        "UPDATE mod_reporting.export_records "
        "SET layout_code = 'orders.plain', layout_version = 1"
    )
    with pytest.raises(ProgrammingError, match="are kept"):
        command.downgrade(_config(), "reporting@rp_0009_file_layouts")
    run(
        "UPDATE mod_reporting.export_records "
        "SET layout_code = NULL, layout_version = NULL, "
        "saw_all = '[\"orders.all\"]'"
    )
    with pytest.raises(ProgrammingError, match="are kept"):
        command.downgrade(_config(), "reporting@rp_0009_file_layouts")
    run("UPDATE mod_reporting.export_records SET state = 'expired'")
    command.downgrade(_config(), "reporting@rp_0009_file_layouts")
    assert run("SELECT count(*) FROM mod_reporting.export_records")[0][0] == 1
    command.upgrade(_config(), "heads")
    engine.dispose()
