"""The package's own tests need only the kernel, the five owners and a
PostgreSQL named by TEST_DATABASE_URL; no assembly."""

from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://unit-test:unit-test@127.0.0.1:59999/unit-test"
)
