"""Shared PostgreSQL helpers for the clock tests (no tests here).

Needs ``TEST_DATABASE_URL`` pointing at a superuser connection to a throwaway
server. ``OE_TEST_DATABASE`` names the database to (re)create (default: a
random one); ``OE_TEST_LOCK_DIR`` is a directory used as a lock (``mkdir``)
while roles and migrations are set up on a server shared with other runs.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

HERE = Path(__file__).resolve().parent
SAVED = HERE / "saved"


def url_for(base_url: str, database: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{database}"


def superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set; the escalations need PostgreSQL")
    return url


@contextmanager
def setup_lock() -> Iterator[None]:
    """Hold the shared-server lock (a directory) while roles/migrations run."""
    path = os.getenv("OE_TEST_LOCK_DIR")
    if not path:
        yield
        return
    deadline = time.monotonic() + 600
    while True:
        try:
            os.mkdir(path)
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise TimeoutError("the setup lock stayed taken")
            time.sleep(1)
    try:
        yield
    finally:
        os.rmdir(path)


def alembic_config(admin_url: str):
    import dotmac_kernel
    import dotmac_operational_escalations
    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    kernel_versions = Path(dotmac_kernel.__file__).parent / "migrations" / "versions"
    module_versions = (
        Path(dotmac_operational_escalations.__file__).parent / "migrations" / "versions"
    )
    cfg = Config()
    cfg.set_main_option("script_location", str(HERE / "migration_env"))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join((str(kernel_versions), str(module_versions))),
    )
    return cfg


_ROLES = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
    CREATE ROLE app_admin LOGIN BYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
    CREATE ROLE app_user LOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'platform_api') THEN
    CREATE ROLE platform_api LOGIN; END IF;
END $$;
"""


@contextmanager
def scratch_database(
    prefix: str = "oe", *, shared: bool = False
) -> Iterator[tuple[str, str, str]]:
    """A new database with the application roles set up: (name, admin, app)."""
    superuser = superuser_url()
    name = (shared and os.getenv("OE_TEST_DATABASE")) or f"{prefix}_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with setup_lock():
        with server.connect() as connection:
            connection.execute(text(_ROLES))
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        setup = create_engine(url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            connection.execute(
                text(f'GRANT CONNECT ON DATABASE "{name}" TO platform_api')
            )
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
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


def add_tenant(admin: Engine, slug: str) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tenant, "s": f"{slug}-{tenant.hex[:8]}", "n": slug},
        )
    return tenant


def tenant_session(engine: Engine, tenant: uuid.UUID) -> Session:
    session = Session(engine, expire_on_commit=False)
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    session.execute(text("SET LOCAL lock_timeout = '20s'"))
    return session
