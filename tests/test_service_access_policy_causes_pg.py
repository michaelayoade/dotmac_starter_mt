"""Database test: what the old inputs held becomes causes, for each customer's
service alone. A staff hold stays a staff hold with its own reason."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
LINEAGES = (
    "dotmac-kernel/src/dotmac_kernel",
    "dotmac-customers/src/dotmac_customers",
    "dotmac-services/src/dotmac_services",
    "dotmac-service-access-policy/src/dotmac_service_access_policy",
)
TENANT = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)
HELD, OWING = uuid.UUID(int=11), uuid.UUID(int=12)


def _seed(admin_url: str) -> None:
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        for tenant, slug in ((TENANT, "a"), (OTHER, "b")):
            connection.execute(
                text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, :s, :s)"),
                {"t": tenant, "s": slug},
            )
        for service, signal, said in (
            (HELD, "ADMIN_HOLD", "held for a site visit"),
            (OWING, "COLLECTIONS_HOLD", "collections case"),
        ):
            values = {
                "t": TENANT,
                "s": service,
                "c": str(service),
                "signal": signal,
                "said": said,
            }
            for statement in (
                "INSERT INTO mod_services.service_instances (id, tenant_id, "
                "customer_reference, specification_reference, status) "
                "VALUES (:s, :t, :c, 'plan', 'SUSPENDED')",
                "INSERT INTO mod_serviceaccess.service_access_inputs (id, tenant_id, "
                "service_reference, signal, active, source_reference, observed_at) "
                "VALUES (gen_random_uuid(), :t, :c, :signal, true, :said, now())",
            ):
                connection.execute(text(statement), values)
    admin.dispose()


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
    name = f"causes_{uuid.uuid4().hex[:12]}"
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
        cfg.set_main_option(
            "version_locations",
            " ".join(str(PACKAGES / one / "migrations/versions") for one in LINEAGES),
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(cfg, "se_0002_services_and_causes")
        command.upgrade(cfg, "sap_0003_plan_policy_link")
        _seed(admin)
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


def test_each_input_becomes_one_cause_of_its_own_service(
    migrated: tuple[str, str],
) -> None:
    _admin_url, app_url = migrated
    app = create_engine(app_url)
    read = text(
        "SELECT service_id, kind, source, raised_by FROM mod_services.service_causes"
    )
    set_tenant = text("SELECT set_config('app.current_tenant_id', :t, true)")
    try:
        with app.begin() as connection:
            connection.execute(set_tenant, {"t": str(TENANT)})
            found = {row[0]: tuple(row[1:]) for row in connection.execute(read)}
        assert found == {
            HELD: ("hold", "staff", "held for a site visit"),
            OWING: ("not_paid", "collections", "migration:sap_0004"),
        }
        with app.begin() as connection:
            connection.execute(set_tenant, {"t": str(OTHER)})
            assert connection.execute(read).all() == []
    finally:
        app.dispose()
