"""Shared PostgreSQL helpers (no tests here)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path

import pytest
from dotmac_kernel import display
from dotmac_kernel.models import Party, PartyType
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

HERE = Path(__file__).resolve().parent


def url_for(base_url: str, database: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{database}"


def superuser_url() -> str:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set; reporting needs PostgreSQL")
    return url


def alembic_config(admin_url: str):
    import dotmac_files
    import dotmac_kernel
    import dotmac_reporting

    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    kernel_versions = Path(dotmac_kernel.__file__).parent / "migrations" / "versions"
    module_versions = Path(dotmac_reporting.__file__).parent / "migrations" / "versions"
    files_versions = Path(dotmac_files.__file__).parent / "migrations" / "versions"
    cfg = Config()
    cfg.set_main_option("script_location", str(HERE / "migration_env"))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join(map(str, (kernel_versions, files_versions, module_versions))),
    )
    return cfg


@contextmanager
def scratch_database(name: str, *, lock) -> Iterator[tuple[str, str, str]]:
    superuser = superuser_url()
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with lock():
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        setup = create_engine(url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
    try:
        yield (
            name,
            url_for(superuser, name, user="app_admin"),
            url_for(superuser, name, user="app_user"),
        )
    finally:
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


class Events:
    """The app's event port: what was told."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict]] = []

    def emit(self, db, scope, event) -> None:
        self.seen.append((event.event_type, dict(event.payload)))


def plain_display(monkeypatch) -> None:
    """The app's display settings, as a source: a data object's file needs them."""
    monkeypatch.setattr(
        display,
        "_display_source",
        lambda db, tenant: display.DisplaySettings(UTC, "%Y-%m-%d", "%Y-%m-%d %H:%M"),
    )


def add_tenant(admin: Engine, slug: str) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tenant, "s": f"{slug}-{tenant.hex[:8]}", "n": slug},
        )
    return tenant


def add_person(admin: Engine, tenant: uuid.UUID) -> uuid.UUID:
    """An account, as the access check requires."""
    with Session(admin) as db:
        person = Party(
            tenant_id=tenant, party_type=PartyType.person, display_name="Person"
        )
        db.add(person)
        db.commit()
        return person.id


def tenant_session(engine: Engine, tenant: uuid.UUID) -> Session:
    """A session whose every transaction is scoped to one tenant for row security."""
    session = Session(engine, expire_on_commit=False)

    @event.listens_for(session, "after_begin")
    def _scope(sess, transaction, connection):
        connection.execute(
            text("SELECT set_config('app.current_tenant', :tenant, true)"),
            {"tenant": str(tenant)},
        )

    return session


@contextmanager
def snapshot_session(engine: Engine, tenant: uuid.UUID) -> Iterator[Session]:
    """What ``ExportPorts.snapshot`` gives: one repeatable-read view of a tenant."""
    fixed = engine.execution_options(
        isolation_level="REPEATABLE READ", postgresql_readonly=True
    )
    with tenant_session(fixed, tenant) as db:
        yield db


def run_sql(app: Engine, tenant: uuid.UUID, statement: str, **params) -> int:
    """One statement as the application role, scoped to a tenant, committed."""
    with app.begin() as connection:
        connection.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        return connection.execute(text(statement), params).rowcount
