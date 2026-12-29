"""The package's own tests. They need the kernel and this package, plus a
PostgreSQL named by TEST_DATABASE_URL (a superuser on a throwaway server) for the
database tests; no assembly."""

from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://unit-test:unit-test@127.0.0.1:59999/unit-test"
)

from pg_fixtures import (  # noqa: F401
    admin_engine,
    app_engine,
    database,
    db,
    scope,
    tenant,
)
