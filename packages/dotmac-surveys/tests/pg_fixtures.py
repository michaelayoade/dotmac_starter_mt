"""PostgreSQL fixtures: one throwaway database per test session.

``TEST_DATABASE_URL`` names a superuser connection on a throwaway server. The
database name is ``S1_TEST_DATABASE`` (default ``s1_test``). Roles are shared by
the whole server, so when ``S1_MIGRATION_LOCK`` names a directory the migration
holds it (``mkdir`` as the lock) and removes it afterwards.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.record_app_key import record_app_key

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Database:
    name: str
    admin_url: str
    app_url: str


def _url_for(base_url: str, database: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{database}"


def _alembic_config(admin_url: str):  # type: ignore[no-untyped-def]
    import dotmac_kernel
    import dotmac_surveys
    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    kernel_versions = Path(dotmac_kernel.__file__).parent / "migrations" / "versions"
    module_versions = Path(dotmac_surveys.__file__).parent / "migrations" / "versions"
    config = Config()
    config.set_main_option("script_location", str(HERE / "migration_env"))
    config.set_main_option("path_separator", "os")
    config.set_main_option(
        "version_locations",
        os.pathsep.join((str(kernel_versions), str(module_versions))),
    )
    return config


@contextmanager
def migration_lock() -> Iterator[None]:
    directory = os.getenv("S1_MIGRATION_LOCK")
    if not directory:
        yield
        return
    deadline = time.monotonic() + 600
    while True:
        try:
            Path(directory).mkdir()
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)
    try:
        yield
    finally:
        Path(directory).rmdir()


def migrate(admin_url: str, target: str) -> None:
    from alembic import command

    with migration_lock():
        command.upgrade(_alembic_config(admin_url), target)


def downgrade(admin_url: str, target: str) -> None:
    from alembic import command

    with migration_lock():
        command.downgrade(_alembic_config(admin_url), target)


def superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set; the rating tests need PostgreSQL")
    return url


@contextmanager
def scratch_database(name: str, *, target: str = "heads") -> Iterator[Database]:
    superuser = superuser_url()
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    # Migrated as the superuser the first time, so the shared roles can be made.
    admin_url = _url_for(superuser, name)
    try:
        migrate(admin_url, target)
        with create_engine(admin_url, isolation_level="AUTOCOMMIT").connect() as c:
            c.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            c.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        if target == "heads":
            recorder = create_engine(admin_url)
            record_app_key(recorder)
            recorder.dispose()
        yield Database(name, admin_url, _url_for(superuser, name, user="app_user"))
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


@pytest.fixture(scope="session")
def database() -> Iterator[Database]:
    with scratch_database(os.getenv("S1_TEST_DATABASE", "s1_test")) as db:
        yield db


@pytest.fixture(scope="session")
def app_engine(database: Database) -> Iterator[Engine]:
    engine = create_engine(database.app_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def admin_engine(database: Database) -> Iterator[Engine]:
    engine = create_engine(database.admin_url)
    yield engine
    engine.dispose()


def add_tenant(admin: Engine, slug: str) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tenant, "s": f"{slug}-{tenant.hex[:8]}", "n": slug},
        )
    return tenant


def tenant_session(engine: Engine, tenant: uuid.UUID) -> Session:
    """A session whose transaction is scoped to one tenant for row security."""
    session = Session(engine, expire_on_commit=False)
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    session.execute(text("SET LOCAL lock_timeout = '20s'"))
    return session


@pytest.fixture
def tenant(admin_engine: Engine) -> uuid.UUID:
    return add_tenant(admin_engine, "t")


@pytest.fixture
def scope(tenant: uuid.UUID) -> TenantScope:
    return TenantScope(tenant)


@pytest.fixture
def db(app_engine: Engine, tenant: uuid.UUID) -> Iterator[Session]:
    session = tenant_session(app_engine, tenant)
    try:
        yield session
    finally:
        session.rollback()
        session.close()
