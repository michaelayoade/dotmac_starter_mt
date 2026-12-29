"""The module's own tests: kernel plus this package, no assembly.

Database tests need a PostgreSQL named by TEST_DATABASE_URL (a superuser
connection to a throwaway server). One database is made for the run and dropped
at the end; roles are shared by the whole server, so creation and migration run
under a lock directory (REPORTING_TEST_LOCK).
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://unit-test:unit-test@127.0.0.1:59999/unit-test"
)


@contextmanager
def server_lock():
    path = os.getenv("REPORTING_TEST_LOCK")
    if not path:
        yield
        return
    lock = Path(path)
    deadline = time.monotonic() + 600
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise RuntimeError("could not take the test server lock") from None
            time.sleep(2)
    try:
        yield
    finally:
        lock.rmdir()


@pytest.fixture(scope="session")
def database():
    from reporting_support import alembic_config, scratch_database

    from alembic import command

    name = os.getenv("REPORTING_TEST_DATABASE", "r1_test")
    with scratch_database(name, lock=server_lock) as (_, admin_url, app_url):
        with server_lock():
            command.upgrade(alembic_config(admin_url), "heads")
        yield admin_url, app_url
