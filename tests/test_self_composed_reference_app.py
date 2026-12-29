"""Every non-vendor module, composed on an EMPTY PostgreSQL database.

The reference app lives in ``tests/reference_app``. Everything that imports the
modules runs in a subprocess, so their tables never reach this test session's
metadata.

The KNOWN_* sets below are open blockers, not permissions. Each is compared for
equality: a new finding fails, and so does a fixed one until its line is removed.
Released migrations are never edited, so each fix is a new revision or a change
to a check, and the latter needs the owner's decision.

Requires real Postgres (``TEST_MIGRATION_DATABASE_URL``, a superuser, on a
cluster whose runtime roles already exist, as after ``make test-db-up``).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from dotmac_kernel import app_keys
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent

#: Live-catalog contract (`dotmac_kernel.migrations.catalog`) on the migrated
#: database, keyed by the object each violation starts with.
KNOWN_CATALOG_VIOLATIONS = frozenset(
    {
        # bi_0023: trigger-fed queue table with no DML grant to platform_api.
        "mod_billing.platform_opening_check_queue",
        # learning, deliberate Academy parity; six keys.
        "mod_learning.chapter_reads.chapter_reads_chapter_id_fkey",
        "mod_learning.subtopic_reads.subtopic_reads_chapter_id_fkey",
        "mod_learning.chapter_bookmarks.chapter_bookmarks_course_id_fkey",
        "mod_learning.chapter_bookmarks.chapter_bookmarks_chapter_id_fkey",
        "mod_learning.chapter_notes.chapter_notes_course_id_fkey",
        "mod_learning.chapter_notes.chapter_notes_chapter_id_fkey",
    }
)

#: Static composition gate (`run_gate`) over the full set, counted per revision.
#: `make migration-gate` only ever composes the four-module reference assembly.
KNOWN_GATE_VIOLATIONS = {
    # `depends_on` names a kernel revision instead of declaring `requires`.
    "ig_0001_connector_cp": 1,
}


def _url(base: str, database: str, user: str) -> str:
    scheme, _, rest = base.rpartition("/")[0].partition("://")
    return f"{scheme}://{user}@{rest.rpartition('@')[2]}/{database}"


def _run(command: str, admin_url: str) -> str:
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


def _report(admin_url: str) -> dict:
    return json.loads(_run("check", admin_url).strip().splitlines()[-1])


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
        admin_url = _url(superuser, name, "app_admin")
        _run("migrate", admin_url)
        yield superuser, name, _report(admin_url)
    finally:
        with server.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


def test_every_lineage_resolves_to_one_applied_head(composed) -> None:
    _, _, report = composed
    assert report["stateful_modules"] > 70, "the composition is vacuous"
    # One head per module lineage, plus the kernel's and the assembly's.
    assert len(report["script_heads"]) == report["stateful_modules"] + 2
    # A head another lineage depends on has no `alembic_version` row of its own.
    assert set(report["applied_heads"]) <= set(report["script_heads"])
    assert report["unreached_revisions"] == []


def test_tenant_tables_are_isolated(composed) -> None:
    _, _, report = composed
    assert report["expected_schemas"] and report["missing_schemas"] == []
    assert report["public_violations"] == []
    found = [v.split(" ", 1)[0].rstrip(":") for v in report["module_violations"]]
    assert sorted(found) == sorted(KNOWN_CATALOG_VIOLATIONS), "\n".join(
        report["module_violations"]
    )


def test_composition_gate_reports_only_known_blockers(composed) -> None:
    _, _, report = composed
    found = Counter(v.split(" ", 1)[0] for v in report["gate_violations"])
    assert found == KNOWN_GATE_VIOLATIONS, "\n".join(report["gate_violations"])


def test_a_second_upgrade_changes_nothing(composed) -> None:
    superuser, name, first = composed
    admin_url = _url(superuser, name, "app_admin")
    _run("migrate", admin_url)
    second = _report(admin_url)
    assert second["applied_heads"] == first["applied_heads"]
    assert second["catalog"] == first["catalog"]


def test_the_composed_app_starts_and_is_healthy(
    composed, tmp_path, monkeypatch
) -> None:
    superuser, name, _ = composed
    # A started app has its main key, with a copy taken.
    monkeypatch.setenv(app_keys.DATABASE_ENV_VAR, _url(superuser, name, "app_admin"))
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "keys"))
    monkeypatch.setenv(app_keys.NAME_ENV_VAR, "reference")
    app_keys.create()
    app_keys.export_copy(tmp_path / "key-copy", "a test passphrase " + name)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ | {
        "DATABASE_URL": _url(superuser, name, "app_user"),
        "PLATFORM_DATABASE_URL": _url(superuser, name, "platform_api"),
        # Without this the app is production, which wants hosts and proxies.
        "ENVIRONMENT": "test",
        # Staff sign-in is limited, as an app is told to declare.
        "ANONYMOUS_RATE_LIMIT_ROUTES": "POST /admin/login,POST /auth/login,"
        "POST /auth/register",
        "ANONYMOUS_RATE_LIMIT_KEY_SECRET": "test-only-sign-in-limit-key-0123456789",
    }
    log = tmp_path / "serve.log"
    with log.open("w") as output:
        server = subprocess.Popen(  # noqa: S603 - fixed module, own port
            [sys.executable, "-m", "tests.reference_app", "serve", str(port)],
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 90
            body = None
            while body is None:
                assert server.poll() is None, log.read_text()[-6000:]
                assert time.monotonic() < deadline, log.read_text()[-6000:]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        body = json.load(r)
                except (URLError, ConnectionError, TimeoutError):
                    time.sleep(0.5)
        finally:
            server.terminate()
            server.wait(timeout=30)
    assert body == {"status": "ok"}
    # Startup seeds are non-fatal, so a failed one only shows in the log.
    lines = log.read_text()
    assert '"level": "WARNING"' not in lines and '"level": "ERROR"' not in lines, lines
