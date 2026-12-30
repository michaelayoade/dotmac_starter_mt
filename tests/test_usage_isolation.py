"""PostgreSQL RLS canary for normalized usage state."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_usage.manifest import module
from sqlalchemy import create_engine, text

from tests.past_the_orm import write_past_the_orm

ROOT = Path(__file__).resolve().parent.parent
KERNEL = ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
VERSIONS = ROOT / "packages/dotmac-usage/src/dotmac_usage/migrations/versions"
CUSTOMERS = ROOT / "packages/dotmac-customers/src/dotmac_customers/migrations/versions"
TABLES = tuple(module.tables)


def _url(base: str, database: str, user: str | None = None) -> str:
    prefix, _, _ = base.rpartition("/")
    if user:
        scheme, _, host = prefix.partition("://")
        prefix = f"{scheme}://{user}@{host.rpartition('@')[2]}"
    return f"{prefix}/{database}"


@pytest.fixture
def migrated() -> Iterator[tuple[str, str]]:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv(
        "TEST_DATABASE_URL"
    )
    if not superuser:
        pytest.skip("PostgreSQL URL required")
    name = f"usage_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    admin = _url(superuser, name, "app_admin")
    try:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        cfg.set_main_option("version_locations", f"{KERNEL} {CUSTOMERS} {VERSIONS}")
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(cfg, "heads")
        yield admin, _url(superuser, name, "app_user")
    finally:
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


def test_all_usage_rows_are_cross_tenant_isolated(migrated: tuple[str, str]) -> None:
    admin_url, app_url = migrated
    tenants = (uuid.uuid4(), uuid.uuid4())
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        for index, tenant in enumerate(tenants):
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :slug)"
                ),
                {"id": tenant, "slug": f"u-{index}"},
            )
            day, service = uuid.uuid4(), uuid.uuid4()
            values = {"tenant": tenant, "service": service, "day": day}
            for statement in (
                "INSERT INTO mod_usage.usage_session_reports (id, tenant_id, source,"
                " session_ref, service_id, reported_at, in_total, out_total,"
                " used_in, used_out, day) VALUES (gen_random_uuid(), :tenant,"
                " 'nas', 'session', :service, now(), 1, 1, 1, 1, current_date)",
                "INSERT INTO mod_usage.usage_days (id, tenant_id, service_id, day,"
                " in_bytes, out_bytes, correction_bytes, total_bytes) VALUES"
                " (:day, :tenant, :service, current_date, 1, 1, 0, 2)",
                "INSERT INTO mod_usage.usage_day_corrections (id, tenant_id, day_id,"
                " delta_bytes, reason, corrected_by, corrected_at) VALUES"
                " (gen_random_uuid(), :tenant, :day, 1, 'test', 'test', now())",
                "INSERT INTO mod_usage.usage_meters (id, tenant_id, service_id)"
                " VALUES (gen_random_uuid(), :tenant, :service)",
                "INSERT INTO mod_usage.usage_accepted_months (id, tenant_id,"
                " service_id, period_start, unread_days, reason, accepted_by,"
                " accepted_at) VALUES (gen_random_uuid(), :tenant, :service,"
                " current_date, '', 'test', 'test', now())",
                "INSERT INTO mod_usage.usage_feed_places (id, tenant_id)"
                " VALUES (gen_random_uuid(), :tenant)",
            ):
                write_past_the_orm(connection, text(statement), values)
    admin.dispose()
    app = create_engine(app_url)
    try:
        for tenant in tenants:
            with app.begin() as connection:
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :tenant, true)"),
                    {"tenant": str(tenant)},
                )
                for table in TABLES:
                    query = f"SELECT tenant_id FROM mod_usage.{table}"  # noqa: S608
                    assert set(connection.execute(text(query)).scalars()) == {tenant}
    finally:
        app.dispose()
