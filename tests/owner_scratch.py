"""A database of a test's own, reached as the owner.

For a proof that migrates a chosen set of lineages: that cannot run in the
shared database (already at every head) or as the application login.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text

#: ``public.app_current_tenant_id`` as the kernel's migrations leave it, for a
#: database a test builds by hand.
TENANT_FUNCTION = """
CREATE FUNCTION public.app_current_tenant_id()
RETURNS pg_catalog.uuid
LANGUAGE plpgsql
STABLE
AS $$
BEGIN
    RETURN NULLIF(pg_catalog.current_setting('app.current_tenant', true), '')
           ::pg_catalog.uuid;
EXCEPTION
    WHEN invalid_text_representation THEN
        RETURN NULL;
END;
$$
"""


@contextmanager
def owner_scratch_database(prefix: str) -> Iterator[str]:
    """Yield the owner's URL of an empty database, dropped on the way out."""
    owner = os.environ["TEST_MIGRATION_DATABASE_URL"]
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    url = f"{owner.rpartition('/')[0]}/{name}"
    server = create_engine(owner, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        setup = create_engine(url, isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
        yield url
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
