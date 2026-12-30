"""The reference application on a database of its own, for the tests that read
it. The modules are imported in a process of their own, never here.

Requires real Postgres (``TEST_MIGRATION_DATABASE_URL``, a superuser).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]


def url_of(base: str, database: str, user: str) -> str:
    scheme, _, rest = base.rpartition("/")[0].partition("://")
    return f"{scheme}://{user}@{rest.rpartition('@')[2]}/{database}"


def run_command(command: str, admin_url: str) -> str:
    env = os.environ | {
        "MIGRATION_DATABASE_URL": admin_url,
        "DATABASE_URL": admin_url,
    }
    result = subprocess.run(  # noqa: S603 - fixed module, own command names
        [sys.executable, "-m", "tests.reference_app", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, f"{command} failed:\n{result.stderr[-6000:]}"
    return result.stdout


def reported(admin_url: str) -> dict:
    return json.loads(run_command("check", admin_url).strip().splitlines()[-1])


@pytest.fixture(scope="module")
def composed() -> Iterator[tuple[str, str, dict]]:
    """(superuser URL, database name, report) for one freshly migrated database."""
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not superuser:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set — this needs Postgres")
    name = f"self_composed_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        setup = create_engine(
            f"{superuser.rpartition('/')[0]}/{name}", isolation_level="AUTOCOMMIT"
        )
        with setup.connect() as conn:
            conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO platform_api'))
            conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
        admin_url = url_of(superuser, name, "app_admin")
        run_command("migrate", admin_url)
        yield superuser, name, reported(admin_url)
    finally:
        with server.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()
